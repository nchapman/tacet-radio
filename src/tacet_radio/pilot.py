"""Small, opt-in connectivity experiment. Never follow redirects or fetch nested media."""

from __future__ import annotations

import argparse
import json
import re
import socket
import ssl
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPSConnection
from ipaddress import IPv4Address
from pathlib import Path
from time import monotonic
from urllib.parse import quote, urlsplit

from .download import _get
from .intake import Row
from .probe import detect_format
from .util import write_json_atomic


def health_signal(row: Row) -> str:
    if row.get('ssl_error'):
        return 'ssl_flag'
    checked = row.get('lastchecktime_iso8601')
    if not checked or checked != row.get('lastcheckoktime_iso8601'):
        return 'check_gap'
    return 'ordinary'


def pilot_host(url: str) -> str | None:
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname or ''
        if parts.scheme != 'https' or parts.port not in (None, 443) or parts.username is not None:
            return None
    except ValueError:
        return None
    return host if re.fullmatch(r'[a-z0-9.-]+\.[a-z]{2,}', host) else None


def sample(rows: list[Row], queues: Row, size: int = 60) -> dict[str, list[Row]]:
    """Stable UUID order, one request per hostname across all strata."""
    first = set(queues.get('ready', [])) | set(queues.get('assess_together', []))
    sparse = set(queues.get('sparse_metadata', []))
    strata = {k: [] for k in ('ssl_flag', 'check_gap', 'sparse', 'ordinary')}
    for row in rows:
        key = 'rb-' + row['stationuuid']
        if key in sparse:
            strata['sparse'].append(row)
        elif key in first:
            strata[health_signal(row)].append(row)
    seen = set()
    result = {}
    for label, pool in strata.items():
        selected = []
        for row in sorted(pool, key=lambda r: r['stationuuid']):
            host = pilot_host(row['url'])
            if not host or host in seen:
                continue
            seen.add(host)
            selected.append(row)
            if len(selected) == size:
                break
        result[label] = selected
    return result


class _PublicHTTPS(HTTPSConnection):
    """Use only a validated public IPv4 address; keep the original name for TLS."""

    def connect(self):
        addresses = socket.getaddrinfo(self.host + '.', 443, socket.AF_INET, socket.SOCK_STREAM)
        ips = [IPv4Address(a[4][0]) for a in addresses]
        if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
            raise OSError('Not a public IPv4 destination')
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
            raw.settimeout(self.timeout)
            raw.connect((str(ips[0]), 443))
            self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)


def observe(row: Row) -> Row:
    host = pilot_host(row['url'])
    if not host:
        raise ValueError('Pilot requires a standard HTTPS stream hostname')
    parts = urlsplit(row['url'].strip())
    target = parts.path or '/'
    if parts.query:
        target += '?' + parts.query
    conn = _PublicHTTPS(host, 443, timeout=3)
    result = _get(conn, quote(target, safe="/%?:@!$&'()*+,;=[]"), monotonic() + 8, 5, 4096, False)
    outcome = {'uuid': row['stationuuid']}
    if isinstance(result, str):
        return {**outcome, 'status': 'redirect'}
    if result is None:
        return {**outcome, 'status': 'inconclusive'}
    body, headers = result
    fmt = detect_format(headers.get('Content-Type'), body, row['url'])
    if body.lstrip().lower().startswith((b'<!doctype html', b'<html', b'{')):
        fmt = 'non_audio'
    return {**outcome, 'status': fmt, 'bytes': len(body),
            'icy_name': bool(headers.get('icy-name')), 'icy_url': bool(headers.get('icy-url'))}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('triage', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--live', action='store_true', help='perform up to 240 public HTTPS stream GETs')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('choose a new output path to avoid repeating a pilot')
    samples = sample(json.loads(args.snapshot.read_text()), json.loads(args.triage.read_text())['queues'])
    if not args.live:
        print({label: len(rows) for label, rows in samples.items()})
        return
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        report = {label: list(pool.map(observe, rows)) for label, rows in samples.items()}
    write_json_atomic(args.output, report)
    for label, outcomes in report.items():
        print(label, Counter(r['status'] for r in outcomes))


if __name__ == '__main__':
    main()
