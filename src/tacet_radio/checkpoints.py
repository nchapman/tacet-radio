"""Guard the input snapshot and track the cost of resumable radio batches."""
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re

from . import enrich, search
from .editorial import digest

ROOT = Path('data/pipeline')
BASE = ('listening.json', 'shortlist.json', 'homepages.json', 'registry.sqlite', 'banks.json')
INPUTS = (*BASE, 'listening-review.json', 'verified.json')


def fingerprint(names=INPUTS):
    files = [Path('data') / name for name in names]
    files.append(Path(__file__).with_name('radio-genres.json'))
    hashes = {}
    for path in files:
        with path.open('rb') as stream:
            hashes[path.name] = hashlib.file_digest(stream, 'sha256').hexdigest()
    return digest(hashes)


@contextmanager
def exclusive():
    import fcntl
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / '.writer.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError('Another pipeline writer is active') from exc
        yield


def production_view():
    from . import harvest, listening, renditions, review_queue

    def load(name):
        return json.loads(Path('data', name + '.json').read_text())

    ready, flagged = load('listening'), load('listening-review')
    shortlist = load('shortlist')
    if {m for c in (ready | flagged).values() for m in c['members']} != shortlist.keys():
        raise ValueError('Stale input snapshot: incomplete listening partitions; rebuild from shortlist')
    extra, audit = {}, {}
    if flagged:
        groups = harvest.candidates()
        original, _ = listening.build(groups, shortlist, load('verified'))
        if original != ready | flagged:
            raise ValueError('Stale listening partitions; rebuild from verified streams')
        extra, audit = review_queue.resolve(ready, flagged, groups)
        renditions.combine(extra, audit, groups)
    if any(c['review'] for c in ready.values()):
        raise ValueError('Unresolved card in ready partition')
    order = listening.listening_order(ready) + listening.listening_order(extra)
    return ready | extra, order, audit


def matches(batch, frozen, snapshot, prefix):
    if batch.get('inputs') == frozen and batch.get('snapshot') == snapshot:
        return True
    # Only the unchanged first partition may reuse pre-resolution checkpoints.
    count, old_inputs, old_snapshot = prefix
    return (batch.get('inputs') == old_inputs and batch.get('snapshot') == old_snapshot
            and batch['offset'] + len(batch['rows']) <= count)


def legacy_prefix():
    ready = json.loads(Path('data/listening.json').read_text())
    return len(ready), fingerprint(BASE), digest(ready)


def resume_offset(order, inputs, version, snapshot):
    prefix = legacy_prefix()
    offset = 0
    paths = [p for p in ROOT.glob('*.json') if re.fullmatch(r'\d+-\d+', p.stem)]
    for path in sorted(paths, key=lambda p: int(p.stem.split('-')[0])):
        try:
            batch = json.loads(path.read_text())
            rows = batch['rows']
            end = offset + len(rows)
            current = (matches(batch, inputs, snapshot, prefix) and batch['catalog']['genre_model'] == version
                       and batch['offset'] == offset)
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f'Invalid checkpoint: {path}') from exc
        if (not current or not isinstance(rows, dict) or not rows or path.stem != f'{offset}-{end}'
                or list(rows) != order[offset:end]):
            raise ValueError(f'Stale, overlapping or incomplete checkpoint: {path}')
        offset = end
    return offset


def cached_keys():
    return ({p.stem for p in enrich.CACHE.glob('*.json')},
            {p.stem for p in search.CACHE.glob('*.attempt')})


def usage_since(before):
    # Account for completed in-flight requests even if a sibling failed mid-batch.
    models, searches = cached_keys()
    new_models, new_searches = models - before[0], searches - before[1]
    costs, uncertain = [], []
    for key in sorted(new_models):
        try:
            answer = json.loads((enrich.CACHE / f'{key}.json').read_text())
            costs.append(enrich.reported_cost(answer, {}))
        except (ValueError, OSError, RecursionError):
            uncertain.append(key)
    return {'at': datetime.now(timezone.utc).isoformat(), 'router_usd': math.fsum(costs),
            'unknown_billing': uncertain, 'router_new': len(new_models), 'search_attempts': len(new_searches)}, new_searches


def record(start, end, before, batch, inputs):
    entry, new_searches = usage_since(before)
    entry.update(inputs=inputs, start=start, end=end, complete=batch is not None)
    if batch is not None:
        rows = batch['rows'].values()
        calls = {r[field]['request'] for r in rows for field in ('initial', 'selection')
                 if 'request' in r.get(field, {})}
        calls.update(k for r in rows for k in r.get('description_run', {}).get('calls', {}).values())
        queries = {r['search']['request']: r['search'] for r in rows if 'search' in r}
        entry.update(router_cached=len(calls & before[0]),
                     search_cached=sum(k not in new_searches and 'search_id' in q for k, q in queries.items()),
                     search_failed=sum(q.get('status') == 'failed' for q in queries.values()),
                     statuses=Counter(r['status'] for r in rows),
                     artwork=sum(bool(s['artwork']) for s in batch['catalog']['stations']))
    with (ROOT / 'usage.jsonl').open('a', encoding='utf-8') as ledger:
        ledger.write(json.dumps(entry) + '\n')
    print(f"{start}:{end} new USD {entry['router_usd']:.6f}; {len(new_searches)} new search attempts; "
          f"{entry.get('statuses', 'interrupted')}", flush=True)
    return entry
