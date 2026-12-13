"""One corrective card attempt per screened rejection, followed by ordinary verification."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import json

from . import enrich, staged
from .editorial import digest


CORRECTION = '''Correct the rejected card, addressing the specific critique across all fields.
Neither the rejected card nor the critique is evidence. Check the cited facts against the original
excerpts. Remove unsupported claims rather than guessing. Abstain with an empty description if
exact feed identity is uncertain or support for a distinctive, durable card is insufficient.'''


def rewrite_request(run):
    payload = staged.request_for('write', run, cards=True)
    system, user = payload['messages']
    system['content'] += '\n' + CORRECTION
    data = json.loads(user['content'])
    data.update(excerpts={str(i): source['text'] for i, source in enumerate(run['sources'])},
                rejected=run['candidate'], critique=run['verdict'])
    user['content'] = json.dumps(data, ensure_ascii=False)
    payload['response_format']['json_schema']['name'] = 'rewrite'
    return payload


def rewrite(runs, token, budget, workers=4):
    """Return updated description runs without modifying the original rejections.

    Only new completions count toward the USD threshold, checked between worker groups.
    With no token or after reaching the threshold, a cache miss raises ValueError.
    """
    rows = {}
    for key, run in runs.items():
        row = {**run, 'calls': dict(run.get('calls', {})), 'status': 'write'}
        for field in ('candidate', 'verdict', 'card'):
            row.pop(field, None)
        rows[key] = row

    spent = 0.0
    with ThreadPoolExecutor(workers) as pool:
        for stage, call in (('write', 'rewrite'), ('verify', 'reverify')):
            requests, targets = {}, defaultdict(list)
            for key, row in rows.items():
                if row['status'] != stage:
                    continue
                payload = (rewrite_request(runs[key]) if stage == 'write'
                           else staged.request_for('verify', row, cards=True))
                fingerprint = digest(payload)
                requests[fingerprint] = payload
                targets[fingerprint].append(key)
                row['calls'][call] = fingerprint

            keys = list(requests)
            for start in range(0, len(keys), workers):
                batch = keys[start:start + workers]
                futures = {k: pool.submit(enrich.completion, requests[k], token if spent < budget else None)
                           for k in batch}
                for k, future in futures.items():
                    answer, new = future.result()
                    if new:
                        spent += enrich.reported_cost(answer, requests[k])
                    output = staged.decode(answer)
                    for key in targets[k]:
                        row = rows[key]
                        status = staged.advance(stage, row, output, cards=True)
                        row['status'] = 'invalid' if status == 'shorten' else status
    return rows
