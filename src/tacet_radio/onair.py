"""Opt-in, bounded ICY metadata snapshots for explicitly selected channel banks."""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from .editorial import digest
from .harvest import fetch
from .intake import Row, stream_hold
from .probe import _parse_pls, detect_format
from .util import write_json_atomic

# Editorial sampling scope, not assertions of network ownership. Never treat
# generic hosting platforms as broadcasters based on their channel count.
SITES = {
    'radcap.ru': 'caprice', 'radioart.com': 'radio-art',
    'australiandigitalradio.com': 'australian-digital', 'radiobob.de': 'radio-bob',
    'fluxfm.de': 'fluxfm', 'somafm.com': 'somafm',
    'exclusive.radio': 'exclusively', 'play.exclusive.radio': 'exclusively',
}
CACHE = Path('.cache/onair-v1')
LIMIT = 36 * 1024


def bank(row: Row) -> str | None:
    if row['domain'] == 'play.you.radio':
        if urlsplit(row['best']['url']).path.startswith(('/er/', '/er-app/')):
            return 'exclusively'
        return None
    return SITES.get(row['domain'])


def stream_title(body: bytes, interval: str) -> str:
    if not re.fullmatch('[0-9]{1,5}', interval):
        return ''
    offset = int(interval)
    if not offset or offset >= len(body):
        return ''
    size = body[offset] * 16
    block = body[offset + 1:offset + 1 + size]
    if len(block) != size:
        return ''
    match = re.search(rb"StreamTitle='(.*?)';(?:StreamUrl=|\x00|$)", block, re.I)
    return ' '.join(match[1].decode('utf-8', 'replace').split())[:300] if match else ''


def observe(url: str) -> Row:
    for hop in range(2):
        if stream_hold(url):
            break
        result = fetch(url, LIMIT, icy=True)
        if not result:
            break
        body, headers, final = result
        kind = detect_format(headers.get('Content-Type'), body, final)
        if kind == 'playlist' and not hop and len(body) < 4096:
            targets = _parse_pls(body) if body.lstrip().lower().startswith(b'[playlist]') else [
                line.strip() for line in body.decode('utf-8', 'replace').splitlines()
                if line.strip() and not line.strip().startswith('#')]
            if not targets:
                break
            try:
                url = urljoin(final, targets[0])
            except ValueError:
                break
            continue
        return {'kind': kind, 'name': ' '.join(headers.get('icy-name', '').split())[:200],
                'title': stream_title(body, headers.get('icy-metaint', ''))}
    return {'kind': 'unavailable'}


def cached(url: str, snapshot: str, live: bool) -> Row:
    path = CACHE / snapshot / f'{digest(url)}.json'
    if path.exists():
        return json.loads(path.read_text())
    if not live:
        raise ValueError(f'No cached observation: {path}; use --live')
    row = {**observe(url), 'observed_at': datetime.now(timezone.utc).isoformat()}
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, row)
    return row


def schedule(urls):
    # Spread large banks across the run rather than queueing workers on one host.
    by_host = defaultdict(list)
    for u in sorted(urls, key=lambda u: (urlsplit(u).path, u)):
        by_host[urlsplit(u).hostname].append(u)
    return [url for _, url in sorted((i / len(group), u) for group in by_host.values()
                                      for i, u in enumerate(group))]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', choices=('first', 'second'))
    parser.add_argument('--live', action='store_true')
    args = parser.parse_args()
    view = json.loads(Path('data/listening.json').read_text())
    urls = {r['best']['url'] for r in view.values() if bank(r) and r['best']['format'] != 'hls'}
    with ThreadPoolExecutor(16) as pool:
        rows = list(pool.map(lambda u: cached(u, args.snapshot, args.live), schedule(urls)))
    print(len(rows), Counter(r['kind'] for r in rows), sum(bool(r.get('title')) for r in rows), 'titles')


if __name__ == '__main__':
    main()
